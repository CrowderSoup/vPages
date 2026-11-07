"""Waitlist joins. A row counts, and holds its username, only after confirmation."""

from __future__ import annotations

import secrets
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.urls import reverse
from django.utils import timezone

from apps.pages.names import RESERVED, is_label, normalize_label, provider_for_email
from apps.users.models import User

from .models import WaitlistAttempt, WaitlistEntry, hash_token, username_held_by_someone_else

IP_LIMIT = 8
IP_WINDOW = timedelta(hours=1)
EMAIL_LIMIT = 3
EMAIL_WINDOW = timedelta(days=1)


def client_ip(request) -> str:
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if settings.TRUST_X_FORWARDED_FOR and forwarded:
        parts = [part.strip() for part in forwarded.split(",") if part.strip()]
        if parts:
            return parts[-1]
    return request.META.get("REMOTE_ADDR") or "0.0.0.0"


def check_username(raw: str, email: str = "") -> str:
    label = normalize_label(raw)
    if not is_label(label) or label in RESERVED:
        raise ValidationError(
            "Usernames are one label: lowercase letters, digits, and hyphens, "
            "and not a reserved name like www, api, or mail."
        )
    if User.objects.filter(handle=label).exists():
        raise ValidationError(f"{label} is already in use.")
    if username_held_by_someone_else(label, email):
        raise ValidationError(f"{label} is already held.")
    return label


def rate_limited(ip: str, email: str) -> bool:
    now = timezone.now()
    WaitlistAttempt.objects.filter(created_at__lt=now - EMAIL_WINDOW).delete()
    ip_hits = WaitlistAttempt.objects.filter(ip=ip, created_at__gte=now - IP_WINDOW).count()
    email_hits = WaitlistAttempt.objects.filter(email=email, created_at__gte=now - EMAIL_WINDOW).count() if email else 0
    if ip_hits >= IP_LIMIT or email_hits >= EMAIL_LIMIT:
        return True
    WaitlistAttempt.objects.create(ip=ip, email=email)
    return False


def join(ip: str, username: str, email: str) -> str:
    """Returns 'confirmed', 'joined', or raises ValidationError. 'limited' is also raised as ValidationError."""
    email = (email or "").strip().lower()
    try:
        validate_email(email)
    except ValidationError as exc:
        raise ValidationError("Enter an email address.") from exc
    if rate_limited(ip, email):
        raise ValidationError("Too many attempts from here. Try again later.")
    label = check_username(username, email)
    existing = WaitlistEntry.objects.filter(email=email).first()
    if existing and existing.confirmed:
        return "already"

    token = secrets.token_urlsafe(32)
    expires = timezone.now() + timedelta(hours=settings.WAITLIST_CONFIRM_HOURS)
    with transaction.atomic():
        entry, _created = WaitlistEntry.objects.update_or_create(
            email=email,
            defaults={
                "preferred_username": label,
                "provider": provider_for_email(email),
                "token_hash": hash_token(token),
                "confirmed_at": None,
                "confirm_expires_at": expires,
            },
        )
    try:
        send_mail(
            subject="Confirm your vPages waitlist spot",
            message=_message(entry, token),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[email],
            fail_silently=False,
        )
    except Exception:
        entry.delete()
        raise ValidationError("Couldn't send the confirmation email. Try again in a minute.") from None
    return "joined"


def confirm(token: str) -> WaitlistEntry:
    with transaction.atomic():
        entry = (
            WaitlistEntry.objects.select_for_update()
            .filter(token_hash=hash_token(token or ""))
            .first()
        )
        if entry is None:
            raise ValidationError("This confirmation link doesn't work. Join the list again.")
        if entry.confirmed_at:
            return entry
        if not entry.confirmation_open():
            raise ValidationError("That link has expired. Join the list again.")
        if username_held_by_someone_else(entry.preferred_username, entry.email):
            raise ValidationError(
                f"{entry.preferred_username} is already held. Join the list again with a different username."
            )
        entry.confirmed_at = timezone.now()
        try:
            with transaction.atomic():
                entry.save(update_fields=["confirmed_at"])
        except IntegrityError:
            raise ValidationError(
                f"{entry.preferred_username} is already held. Join the list again with a different username."
            ) from None
    return entry


def review_rows() -> tuple[list[dict], list]:
    """Confirmed rows are the demand count. Pending rows are everyone still unconfirmed."""
    now = timezone.now()
    handles = set(User.objects.values_list("handle", flat=True))
    confirmed = list(WaitlistEntry.objects.filter(confirmed_at__isnull=False))
    counts: dict[str, int] = dict(
        WaitlistEntry.objects.filter(confirmed_at__isnull=False)
        .values("preferred_username")
        .annotate(n=Count("id"))
        .values_list("preferred_username", "n")
    )
    rows = []
    for entry in confirmed:
        rows.append(
            {
                "entry": entry,
                "collision": counts.get(entry.preferred_username, 0) > 1 or entry.preferred_username in handles,
            }
        )
    pending = WaitlistEntry.objects.filter(confirmed_at__isnull=True, confirm_expires_at__gte=now)
    return rows, list(pending)


def _message(entry: WaitlistEntry, token: str) -> str:
    link = f"{settings.PUBLIC_URL}{reverse('waitlist-confirm', kwargs={'token': token})}"
    return (
        f"Someone asked for the vPages username {entry.preferred_username} with this email address.\n\n"
        f"Confirm it: {link}\n\n"
        "The link expires in two days. Confirming holds this username for you. "
        "It does not create an account or a site.\n"
    )
