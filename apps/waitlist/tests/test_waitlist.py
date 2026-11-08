import re
from datetime import timedelta

import pytest
from django.core import mail
from django.core.exceptions import ValidationError
from django.test import Client
from django.utils import timezone

from apps.pages.names import provider_for_email
from apps.users.models import User
from apps.waitlist.models import WaitlistEntry
from apps.waitlist.services import confirm, invite, join, review_rows


def test_provider_comes_from_the_mailbox():
    assert provider_for_email("a@gmail.com") == "google"
    assert provider_for_email("a@outlook.com") == "microsoft"
    assert provider_for_email("a@icloud.com") == "apple"
    assert provider_for_email("a@example.com") == "other"


def test_join_sends_a_link_and_does_not_count_until_confirm(db):
    assert join("127.0.0.1", "Ada", "ada@gmail.com") == "joined"
    entry = WaitlistEntry.objects.get()
    assert entry.preferred_username == "ada"
    assert entry.provider == "google"
    assert entry.confirmed_at is None
    assert "holds this username" in mail.outbox[0].body
    token = _token(mail.outbox[0].body)
    confirmed = confirm(token)
    assert confirmed.confirmed_at is not None
    assert confirm(token).confirmed_at == confirmed.confirmed_at


def test_honeypot_is_dropped(db):
    response = Client().post("/waitlist/", {"username": "ada", "email": "ada@gmail.com", "company": "spam"})
    assert response.status_code == 200
    assert not WaitlistEntry.objects.exists()


def test_email_header_breaks_are_rejected(db):
    with pytest.raises(ValidationError, match="Enter an email address."):
        join("127.0.0.1", "ada", "a@b.com\nBcc:x@y.com")
    assert not WaitlistEntry.objects.exists()


def test_reserved_and_taken_names_are_rejected(db):
    User.objects.create_user("alice", email="alice@example.com", handle="alice")
    with pytest.raises(ValidationError, match="reserved"):
        join("127.0.0.1", "www", "a@gmail.com")
    with pytest.raises(ValidationError, match="already in use"):
        join("10.0.0.2", "alice", "b@gmail.com")


def _confirmed(username: str, email: str, **extra) -> WaitlistEntry:
    return WaitlistEntry.objects.create(
        email=email,
        preferred_username=username,
        provider="other",
        confirmed_at=timezone.now(),
        **extra,
    )


def _token(message: str) -> str:
    link = re.search(r"https?://\S+", message).group(0)
    return link.rstrip("/").rsplit("/", 1)[-1]


def test_confirming_holds_the_username(db):
    join("127.0.0.1", "ada", "a@gmail.com")
    join("127.0.0.2", "ada", "b@outlook.com")
    first, second = list(WaitlistEntry.objects.order_by("id"))
    confirm(_token(mail.outbox[0].body))
    with pytest.raises(ValidationError, match="already held"):
        confirm(_token(mail.outbox[1].body))
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.confirmed_at is not None
    assert second.confirmed_at is None
    with pytest.raises(ValidationError, match="already held"):
        join("127.0.0.3", "ada", "c@icloud.com")
    rows, pending = review_rows()
    assert len(rows) == 1
    assert rows[0]["entry"].email == "a@gmail.com"
    assert rows[0]["collision"] is False
    assert [entry.email for entry in pending] == ["b@outlook.com"]


def test_the_holder_can_sign_in_under_that_name(db):
    from apps.pages.names import handle_for_new_user

    join("127.0.0.1", "ada", "ada@gmail.com")
    confirm(_token(mail.outbox[0].body))
    assert handle_for_new_user({"preferred_username": "ada", "email": "ada@gmail.com"}, "sub-ada") == "ada"
    other = handle_for_new_user({"preferred_username": "ada", "email": "other@example.com"}, "sub-other")
    assert other != "ada"
    assert other.startswith("ada-")


def test_expired_link_does_not_confirm(db):
    join("127.0.0.1", "ada", "ada@gmail.com")
    entry = WaitlistEntry.objects.get()
    entry.confirm_expires_at = timezone.now() - timedelta(hours=1)
    entry.save(update_fields=["confirm_expires_at"])
    token = _token(mail.outbox[0].body)
    with pytest.raises(ValidationError, match="expired"):
        confirm(token)
    assert WaitlistEntry.objects.get().confirmed_at is None


def test_same_email_matches_whatever_the_handle_is(db):
    User.objects.create_user("dan", email="brother@example.com", handle="dan")
    _confirmed("darthdan", "brother@example.com")
    row = review_rows()[0][0]
    assert row["collision"] is False
    assert row["signed_in"] is True
    assert row["user"].handle == "dan"
    assert row["ambiguous"] is False


def test_a_held_name_owned_by_another_email_is_a_collision(db):
    User.objects.create_user("darthdan", email="other@example.com", handle="darthdan")
    _confirmed("darthdan", "brother@example.com")
    row = review_rows()[0][0]
    assert row["collision"] is True
    assert row["signed_in"] is False
    assert row["user"] is None


def test_two_accounts_with_one_email_stay_a_collision(db):
    User.objects.create_user("one", email="ada@gmail.com", handle="one")
    User.objects.create_user("two", email="Ada@gmail.com", handle="two")
    _confirmed("ada", "ada@gmail.com")
    row = review_rows()[0][0]
    assert row["ambiguous"] is True
    assert row["collision"] is True
    assert row["user"] is None
    with pytest.raises(ValidationError, match="More than one account"):
        invite(row["entry"].pk)


def test_review_searches_and_filters(db):
    from apps.waitlist.services import review

    matched = _confirmed("darthdan", "brother@example.com")
    User.objects.create_user("dan", email="brother@example.com", handle="dan")
    clash = _confirmed("ada", "ada@gmail.com")
    User.objects.create_user("ada", email="other@example.com", handle="ada")
    invited = _confirmed("bea", "bea@outlook.com", invited_at=timezone.now())
    waiting = WaitlistEntry.objects.create(
        email="wait@gmail.com",
        preferred_username="wait",
        provider="google",
        confirm_expires_at=timezone.now() + timedelta(hours=1),
    )

    assert [row["entry"].pk for row in review("DARTH", "")[0]] == [matched.pk]
    assert [entry.pk for entry in review("wait@gmail.com", "")[1]] == [waiting.pk]
    assert [row["entry"].pk for row in review("", "collision")[0]] == [clash.pk]
    assert review("", "collision")[1] == []
    assert review("", "signed-in")[0][0]["entry"].pk == matched.pk
    assert [row["entry"].pk for row in review("", "invited")[0]] == [invited.pk]
    assert review("", "waiting")[0] == []
    assert [entry.pk for entry in review("", "waiting")[1]] == [waiting.pk]
    assert review("", "confirmed")[1] == []
    assert len(review("", "nope")[0]) == 3
    assert review("", "nope")[1] == [waiting]


def test_invite_sends_the_note_and_revoke_takes_it_back(db):
    from apps.waitlist.services import revoke

    entry = _confirmed("ada", "ada@gmail.com")
    assert invite(entry.pk) == "invited"
    entry.refresh_from_db()
    assert entry.invited_at is not None
    note = mail.outbox[0]
    assert note.subject == "You're invited to vPages"
    assert "ada" in note.body
    assert "ada@gmail.com" in note.body
    assert "http://testserver/" in note.body
    assert revoke(entry.pk) == "withdrawn"
    entry.refresh_from_db()
    assert entry.invited_at is None
    with pytest.raises(ValidationError, match="no invite"):
        revoke(entry.pk)


def test_invite_does_not_stick_when_the_note_fails(db, monkeypatch):
    entry = _confirmed("ada", "ada@gmail.com")

    def boom(*args, **kwargs):
        raise OSError("down")

    monkeypatch.setattr("apps.waitlist.services.send_mail", boom)
    with pytest.raises(ValidationError, match="Couldn't send"):
        invite(entry.pk)
    entry.refresh_from_db()
    assert entry.invited_at is None
    assert mail.outbox == []


def test_an_unconfirmed_row_cannot_be_invited(db):
    entry = WaitlistEntry.objects.create(
        email="ada@gmail.com",
        preferred_username="ada",
        provider="google",
        confirm_expires_at=timezone.now() + timedelta(hours=1),
    )
    with pytest.raises(ValidationError, match="Confirm"):
        invite(entry.pk)
    assert mail.outbox == []


def test_revoke_locks_an_invited_account_and_invite_again_reopens_it(db):
    from datetime import timedelta as delta

    from django.contrib.sessions.backends.db import SessionStore
    from django.contrib.sessions.models import Session
    from oauth2_provider.models import get_access_token_model, get_application_model, get_refresh_token_model

    from apps.waitlist.services import revoke

    user = User.objects.create_user("ada", email="ada@gmail.com", handle="ada")
    other = User.objects.create_user("sam", email="sam@example.com", handle="sam")
    entry = _confirmed("ada", "ada@gmail.com", invited_at=timezone.now())
    ada_session = SessionStore()
    ada_session["_auth_user_id"] = str(user.pk)
    ada_session.create()
    sam_session = SessionStore()
    sam_session["_auth_user_id"] = str(other.pk)
    sam_session.create()
    app = get_application_model().objects.create(
        name="Claude",
        client_type="public",
        authorization_grant_type="authorization-code",
        redirect_uris="https://claude.ai/api/mcp/auth_callback",
    )
    access = get_access_token_model().objects.create(
        user=user,
        token="access-token",
        application=app,
        expires=timezone.now() + delta(hours=1),
    )
    refresh = get_refresh_token_model().objects.create(
        user=user,
        token="refresh-token",
        application=app,
        access_token=access,
    )

    assert revoke(entry.pk) == "locked"
    user.refresh_from_db()
    entry.refresh_from_db()
    refresh.refresh_from_db()
    assert user.is_active is False
    assert entry.invited_at is not None
    assert not Session.objects.filter(session_key=ada_session.session_key).exists()
    assert Session.objects.filter(session_key=sam_session.session_key).exists()
    assert refresh.revoked is not None
    assert not get_access_token_model().objects.filter(pk=access.pk).exists()
    with pytest.raises(ValidationError, match="already locked"):
        revoke(entry.pk)

    assert invite(entry.pk) == "reopened"
    user.refresh_from_db()
    assert user.is_active is True
    assert user.pk
    assert "ada@gmail.com" in mail.outbox[-1].body


def test_revoke_does_not_lock_someone_who_was_never_invited(db):
    from apps.waitlist.services import revoke

    user = User.objects.create_user("darthdan", email="brother@example.com", handle="darthdan")
    entry = _confirmed("darthdan", "brother@example.com")
    with pytest.raises(ValidationError, match="not invited"):
        revoke(entry.pk)
    user.refresh_from_db()
    assert user.is_active is True


def test_ip_rate_limit(db):
    for n in range(8):
        with pytest.raises(ValidationError):
            join("203.0.113.5", "nope!", f"p{n}@gmail.com")
    with pytest.raises(ValidationError, match="Too many"):
        join("203.0.113.5", "ada", "fresh@gmail.com")
