"""Waitlist joins. A row counts, and holds its username, only after confirmation."""

from __future__ import annotations

import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.urls import reverse
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, get_refresh_token_model

from apps.pages.names import RESERVED, is_label, normalize_label, provider_for_email
from apps.users.models import User

from .models import WaitlistAttempt, WaitlistEntry, hash_token, username_held_by_someone_else

REVIEW_FILTERS = ("confirmed", "waiting", "invited", "signed-in", "collision")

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


def accounts_for_email(email: str) -> list[User]:
    """Every account with this mailbox. More than one means we will not guess."""
    cleaned = (email or "").strip().lower()
    if not cleaned:
        return []
    return list(User.objects.filter(email__iexact=cleaned).order_by("id"))


def invited_entry(email: str) -> WaitlistEntry | None:
    """The confirmed invite for this exact mailbox, if an operator has sent one."""
    cleaned = (email or "").strip().lower()
    if not cleaned:
        return None
    return WaitlistEntry.objects.filter(
        email=cleaned,
        confirmed_at__isnull=False,
        invited_at__isnull=False,
    ).first()


def review_rows() -> tuple[list[dict], list]:
    """Confirmed rows are the demand count. Pending rows are everyone still unconfirmed.

    A row matches an account when that account is the only one with the same email.
    The handle can differ. A collision means the held username belongs to a different
    email, two accounts share this email, or two confirmed rows still hold the name.
    """
    now = timezone.now()
    confirmed = list(WaitlistEntry.objects.filter(confirmed_at__isnull=False))
    counts: dict[str, int] = dict(
        WaitlistEntry.objects.filter(confirmed_at__isnull=False)
        .values("preferred_username")
        .annotate(n=Count("id"))
        .values_list("preferred_username", "n")
    )
    by_email: dict[str, list[User]] = {}
    for user in User.objects.exclude(email="").order_by("id"):
        by_email.setdefault(user.email.strip().lower(), []).append(user)
    by_handle = {user.handle: user for user in User.objects.all()}
    rows = []
    for entry in confirmed:
        users = by_email.get(entry.email, [])
        user = users[0] if len(users) == 1 else None
        owner = by_handle.get(entry.preferred_username)
        owner_email = (owner.email or "").strip().lower() if owner else ""
        username_taken = owner is not None and owner_email != entry.email
        rows.append(
            {
                "entry": entry,
                "user": user,
                "ambiguous": len(users) > 1,
                "signed_in": user is not None and user.is_active,
                "locked": user is not None and not user.is_active,
                "invited": entry.invited_at is not None and user is None,
                "collision": len(users) > 1 or username_taken or counts.get(entry.preferred_username, 0) > 1,
            }
        )
    pending = WaitlistEntry.objects.filter(confirmed_at__isnull=True, confirm_expires_at__gte=now)
    return rows, list(pending)


def review(query: str, status: str) -> tuple[list[dict], list]:
    """Search username or email, then keep one status. An unknown status shows everything."""
    needle = (query or "").strip().lower()[:80]
    chosen = status if status in REVIEW_FILTERS else ""

    def matches(entry: WaitlistEntry) -> bool:
        if not needle:
            return True
        return needle in entry.preferred_username or needle in entry.email

    rows, pending = review_rows()
    rows = [row for row in rows if matches(row["entry"])]
    pending = [entry for entry in pending if matches(entry)]
    if chosen == "waiting":
        rows = []
    elif chosen == "confirmed":
        pending = []
    elif chosen == "invited":
        rows = [row for row in rows if row["invited"]]
        pending = []
    elif chosen == "signed-in":
        rows = [row for row in rows if row["signed_in"]]
        pending = []
    elif chosen == "collision":
        rows = [row for row in rows if row["collision"]]
        pending = []
    return rows, pending


def invite(pk: int) -> str:
    """Mark a confirmed email invited and send the note. An inactive account is unlocked."""
    with transaction.atomic():
        entry = WaitlistEntry.objects.select_for_update().filter(pk=pk).first()
        if entry is None:
            raise ValidationError("That waitlist row is gone.")
        if entry.confirmed_at is None:
            raise ValidationError("Confirm the email before inviting.")
        users = accounts_for_email(entry.email)
        if len(users) > 1:
            raise ValidationError(f"More than one account uses {entry.email}.")
        user = users[0] if users else None
        if user is not None and user.is_active:
            raise ValidationError(f"{entry.email} is already signed in.")
        reopened = user is not None
        if user is not None:
            user.is_active = True
            user.save(update_fields=["is_active"])
        entry.invited_at = timezone.now()
        entry.save(update_fields=["invited_at"])
        try:
            send_mail(
                subject="You're invited to vPages",
                message=_invite_message(entry),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[entry.email],
                fail_silently=False,
            )
        except Exception:
            transaction.set_rollback(True)
            raise ValidationError("Couldn't send the invite. Try again in a minute.") from None
    return "reopened" if reopened else "invited"


def revoke(pk: int) -> str:
    """Take an invite back, or lock the invited account and end its sessions."""
    with transaction.atomic():
        entry = WaitlistEntry.objects.select_for_update().filter(pk=pk).first()
        if entry is None:
            raise ValidationError("That waitlist row is gone.")
        users = accounts_for_email(entry.email)
        if len(users) > 1:
            raise ValidationError(f"More than one account uses {entry.email}.")
        user = users[0] if users else None
        if user is not None and user.is_active:
            if entry.invited_at is None:
                raise ValidationError("This person was not invited from the list.")
            user.is_active = False
            user.save(update_fields=["is_active"])
            _end_sessions(user)
            _drop_tokens(user)
            return "locked"
        if user is not None:
            raise ValidationError("This account is already locked.")
        if entry.invited_at is None:
            raise ValidationError("There is no invite to take back.")
        entry.invited_at = None
        entry.save(update_fields=["invited_at"])
    return "withdrawn"


def _end_sessions(user: User) -> None:
    uid = str(user.pk)
    for session in Session.objects.filter(expire_date__gte=timezone.now()).iterator():
        try:
            data = session.get_decoded()
        except Exception:
            continue
        if data.get("_auth_user_id") == uid:
            session.delete()


def _drop_tokens(user: User) -> None:
    refresh = get_refresh_token_model()
    for token in refresh.objects.filter(user=user, revoked__isnull=True):
        token.revoke()
    get_access_token_model().objects.filter(user=user).delete()


def _invite_message(entry: WaitlistEntry) -> str:
    return (
        f"You're invited to vPages. The username {entry.preferred_username} is held for you.\n\n"
        f"Sign in with Google using {entry.email}:\n"
        f"{settings.PUBLIC_URL}/\n\n"
        "Use that Google account. A different Google account will not get in.\n"
    )


def _message(entry: WaitlistEntry, token: str) -> str:
    link = f"{settings.PUBLIC_URL}{reverse('waitlist-confirm', kwargs={'token': token})}"
    return (
        f"Someone asked for the vPages username {entry.preferred_username} with this email address.\n\n"
        f"Confirm it: {link}\n\n"
        "The link expires in two days. Confirming holds this username for you. "
        "It does not create an account or a site.\n"
    )
