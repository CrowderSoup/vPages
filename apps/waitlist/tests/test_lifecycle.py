from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.users.models import User
from apps.waitlist.lifecycle import TRANSITIONS, Event, Stage, allows, require, stage_of
from apps.waitlist.models import WaitlistEntry
from apps.waitlist.services import review_rows


def _entry(email="ada@gmail.com", *, confirmed=True, open_link=True, invited=False):
    now = timezone.now()
    return WaitlistEntry.objects.create(
        email=email,
        preferred_username=email.split("@")[0],
        provider="google",
        confirmed_at=now if confirmed else None,
        confirm_expires_at=now + timedelta(hours=1 if open_link else -1),
        invited_at=now if invited else None,
    )


def _user(handle, email="ada@gmail.com", *, active=True):
    return User.objects.create_user(handle, email=email, handle=handle, is_active=active)


def test_stage_comes_from_the_row_and_its_accounts(db):
    assert stage_of(None) is Stage.NEW
    assert stage_of(_entry("p@gmail.com", confirmed=False)) is Stage.PENDING
    assert stage_of(_entry("e@gmail.com", confirmed=False, open_link=False)) is Stage.EXPIRED
    assert stage_of(_entry("c@gmail.com")) is Stage.CONFIRMED
    assert stage_of(_entry("i@gmail.com", invited=True)) is Stage.INVITED
    signed_in = _entry("s@gmail.com", invited=True)
    _user("s", "s@gmail.com")
    assert stage_of(signed_in) is Stage.SIGNED_IN
    member = _entry("m@gmail.com")
    _user("m", "m@gmail.com")
    assert stage_of(member) is Stage.MEMBER
    locked = _entry("l@gmail.com", invited=True)
    _user("l", "l@gmail.com", active=False)
    assert stage_of(locked) is Stage.LOCKED
    two = _entry("t@gmail.com")
    _user("t1", "t@gmail.com")
    _user("t2", "t@gmail.com")
    assert stage_of(two) is Stage.AMBIGUOUS


@pytest.mark.parametrize("event", [Event.INVITE, Event.REVOKE])
def test_every_refused_operator_move_says_why(event):
    for stage in Stage:
        if stage is Stage.NEW or allows(stage, event):
            continue
        with pytest.raises(ValidationError) as exc:
            require(stage, event)
        assert "Can't" not in exc.value.messages[0], (event, stage)


def test_no_move_leaves_ambiguous_or_member():
    assert not [key for key in TRANSITIONS if key[1] in (Stage.AMBIGUOUS, Stage.MEMBER)]


def test_queue_actions_follow_the_table(db):
    _entry("c@gmail.com")
    _entry("i@gmail.com", invited=True)
    _entry("m@gmail.com")
    _user("m", "m@gmail.com")
    _entry("l@gmail.com", invited=True)
    _user("l", "l@gmail.com", active=False)
    rows = {row["entry"].email: row for row in review_rows()[0]}
    actions = {email: (row["can_invite"], row["can_revoke"]) for email, row in rows.items()}
    assert actions == {
        "c@gmail.com": (True, False),
        "i@gmail.com": (True, True),
        "m@gmail.com": (False, False),
        "l@gmail.com": (True, False),
    }
