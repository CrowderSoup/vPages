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
from apps.waitlist.services import confirm, join, review_rows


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


def test_ip_rate_limit(db):
    for n in range(8):
        with pytest.raises(ValidationError):
            join("203.0.113.5", "nope!", f"p{n}@gmail.com")
    with pytest.raises(ValidationError, match="Too many"):
        join("203.0.113.5", "ada", "fresh@gmail.com")
