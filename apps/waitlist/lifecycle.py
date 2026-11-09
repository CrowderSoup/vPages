"""Where a waitlist row stands, and what may move it.

The stage is derived, not stored. It comes from the row's timestamps and from
the accounts that share its email, because locking and reopening happen on the
account. Every caller reads it from stage_of() and checks a move with require().

    JOIN     NEW, PENDING, EXPIRED -> PENDING
    CONFIRM  PENDING               -> CONFIRMED
    INVITE   CONFIRMED, INVITED    -> INVITED     (INVITED resends the note)
             LOCKED                -> SIGNED_IN   (the account is reopened)
    REVOKE   INVITED               -> CONFIRMED   (the invite is taken back)
             SIGNED_IN             -> LOCKED
    SIGN_IN  INVITED, SIGNED_IN    -> SIGNED_IN   (enforced by accounts.gate)

PENDING lapses into EXPIRED with time. AMBIGUOUS and MEMBER have no moves:
an operator sorts out two accounts on one email by hand, and a MEMBER had an
account before the list was involved.
"""

from __future__ import annotations

from enum import StrEnum

from django.core.exceptions import ValidationError

from apps.users.models import User

from .models import WaitlistEntry


class Stage(StrEnum):
    NEW = "new"  # no row for this email yet
    PENDING = "pending"  # joined, link still open
    EXPIRED = "expired"  # joined, link lapsed
    CONFIRMED = "confirmed"  # holds the username, not invited
    INVITED = "invited"  # invite sent, no account yet
    SIGNED_IN = "signed-in"  # active account, let in from the list
    LOCKED = "locked"  # the account exists and is inactive
    MEMBER = "member"  # active account that was never invited from the list
    AMBIGUOUS = "ambiguous"  # more than one account uses this email


class Event(StrEnum):
    JOIN = "join"
    CONFIRM = "confirm"
    INVITE = "invite"
    REVOKE = "revoke"
    SIGN_IN = "sign-in"


UNCONFIRMED = frozenset({Stage.NEW, Stage.PENDING, Stage.EXPIRED})

TRANSITIONS: dict[tuple[Event, Stage], Stage] = {
    (Event.JOIN, Stage.NEW): Stage.PENDING,
    (Event.JOIN, Stage.PENDING): Stage.PENDING,
    (Event.JOIN, Stage.EXPIRED): Stage.PENDING,
    (Event.CONFIRM, Stage.PENDING): Stage.CONFIRMED,
    (Event.INVITE, Stage.CONFIRMED): Stage.INVITED,
    (Event.INVITE, Stage.INVITED): Stage.INVITED,
    (Event.INVITE, Stage.LOCKED): Stage.SIGNED_IN,
    (Event.REVOKE, Stage.INVITED): Stage.CONFIRMED,
    (Event.REVOKE, Stage.SIGNED_IN): Stage.LOCKED,
    (Event.SIGN_IN, Stage.INVITED): Stage.SIGNED_IN,
    (Event.SIGN_IN, Stage.SIGNED_IN): Stage.SIGNED_IN,
}

# Why a move is refused. {email} is the row's email.
_REFUSALS: dict[tuple[Event, Stage], str] = {
    (Event.CONFIRM, Stage.EXPIRED): "That link has expired. Join the list again.",
    (Event.INVITE, Stage.PENDING): "Confirm the email before inviting.",
    (Event.INVITE, Stage.EXPIRED): "Confirm the email before inviting.",
    (Event.INVITE, Stage.SIGNED_IN): "{email} is already signed in.",
    (Event.INVITE, Stage.MEMBER): "{email} is already signed in.",
    (Event.INVITE, Stage.AMBIGUOUS): "More than one account uses {email}.",
    (Event.REVOKE, Stage.PENDING): "There is no invite to take back.",
    (Event.REVOKE, Stage.EXPIRED): "There is no invite to take back.",
    (Event.REVOKE, Stage.CONFIRMED): "There is no invite to take back.",
    (Event.REVOKE, Stage.MEMBER): "This person was not invited from the list.",
    (Event.REVOKE, Stage.LOCKED): "This account is already locked.",
    (Event.REVOKE, Stage.AMBIGUOUS): "More than one account uses {email}.",
}


def accounts_for_email(email: str) -> list[User]:
    """Every account with this mailbox. More than one means we will not guess."""
    cleaned = (email or "").strip().lower()
    if not cleaned:
        return []
    return list(User.objects.filter(email__iexact=cleaned).order_by("id"))


def stage_of(entry: WaitlistEntry | None, users: list[User] | None = None) -> Stage:
    """The row's stage. Pass `users` when you already have the accounts for its email."""
    if entry is None:
        return Stage.NEW
    if entry.confirmed_at is None:
        return Stage.PENDING if entry.confirmation_open() else Stage.EXPIRED
    if users is None:
        users = accounts_for_email(entry.email)
    if len(users) > 1:
        return Stage.AMBIGUOUS
    if users:
        if not users[0].is_active:
            return Stage.LOCKED
        return Stage.SIGNED_IN if entry.invited_at is not None else Stage.MEMBER
    return Stage.INVITED if entry.invited_at is not None else Stage.CONFIRMED


def allows(stage: Stage, event: Event) -> bool:
    return (event, stage) in TRANSITIONS


def require(stage: Stage, event: Event, entry: WaitlistEntry | None = None) -> Stage:
    """The stage after `event`, or a ValidationError that says why it can't happen."""
    after = TRANSITIONS.get((event, stage))
    if after is not None:
        return after
    message = _REFUSALS.get((event, stage), f"Can't {event} a {stage} row.")
    raise ValidationError(message.format(email=entry.email if entry else ""))
