import pytest
from allauth.account.models import EmailAddress
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.models import SocialAccount, SocialLogin
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory
from django.utils import timezone

from apps.accounts.adapters import AccountAdapter
from apps.accounts.gate import LOCKED, NOT_INVITED, UNVERIFIED, google_identity
from apps.users.models import User
from apps.waitlist.models import WaitlistEntry


def _request():
    request = RequestFactory().post("/")
    SessionMiddleware(lambda req: None).process_request(request)
    request.session.save()
    request._messages = FallbackStorage(request)
    return request


def _text(request) -> str:
    return " ".join(str(item) for item in request._messages)


def _google(email, *, uid=None, verified=True, addresses=None):
    account = SocialAccount(
        provider="google",
        uid=uid or f"sub-{email}",
        extra_data={"email": email, "email_verified": verified},
    )
    return SocialLogin(account=account, email_addresses=addresses or [])


def _invited(username, email):
    return WaitlistEntry.objects.create(
        email=email,
        preferred_username=username,
        provider="google",
        confirmed_at=timezone.now(),
        invited_at=timezone.now(),
    )


def test_a_false_string_is_not_a_verified_email():
    login = SocialLogin(
        account=SocialAccount(
            provider="google",
            uid="sub-false",
            extra_data={"email": "ada@gmail.com", "email_verified": "false"},
        ),
        email_addresses=[EmailAddress(email="ada@gmail.com", verified=True, primary=True)],
    )
    assert google_identity(login) == ("ada@gmail.com", False)
    asserted = _google("Ada@Gmail.com", verified="true")
    asserted.account.extra_data = {"email": "Ada@Gmail.com", "verified_email": "true"}
    assert google_identity(asserted) == ("ada@gmail.com", True)


def test_an_uninvited_google_sign_in_creates_nothing(db):
    request = _request()
    before = User.objects.count()
    with pytest.raises(ImmediateHttpResponse) as caught:
        get_adapter().pre_social_login(request, _google("stranger@gmail.com"))
    assert caught.value.response["Location"] == "/#waitlist"
    assert NOT_INVITED in _text(request)
    assert User.objects.count() == before
    assert not SocialAccount.objects.exists()


def test_google_creates_the_held_username_for_an_invited_email(db):
    _invited("ada", "ada@gmail.com")
    request = _request()
    login = _google("Ada@Gmail.com", uid="google-ada")
    adapter = get_adapter()
    adapter.pre_social_login(request, login)
    assert adapter.is_open_for_signup(request, login) is True
    adapter.save_user(request, login)
    user = User.objects.get(email="ada@gmail.com")
    assert user.handle == "ada"
    assert user.username == "ada"
    assert SocialAccount.objects.filter(user=user, provider="google", uid="google-ada").exists()


def test_a_taken_username_is_suffixed_and_stays_a_collision(db):
    from apps.waitlist.services import review_rows

    User.objects.create_user("ada", email="other@example.com", handle="ada")
    _invited("ada", "ada@gmail.com")
    request = _request()
    login = _google("ada@gmail.com", uid="google-new")
    adapter = get_adapter()
    adapter.pre_social_login(request, login)
    adapter.save_user(request, login)
    user = User.objects.get(email="ada@gmail.com")
    assert user.handle != "ada"
    assert user.handle.startswith("ada-")
    row = review_rows()[0][0]
    assert row["signed_in"] is True
    assert row["collision"] is True


def test_google_attaches_to_the_one_invited_account(db):
    user = User.objects.create_user("ada", email="ada@gmail.com", handle="ada")
    _invited("ada", "ada@gmail.com")
    request = _request()
    get_adapter().pre_social_login(request, _google("ada@gmail.com", uid="google-ada"))
    assert User.objects.filter(email__iexact="ada@gmail.com").count() == 1
    assert SocialAccount.objects.get(provider="google", uid="google-ada").user_id == user.pk


def test_google_refuses_a_pocket_id_account_that_was_never_invited(db):
    User.objects.create_user("ada", email="ada@gmail.com", handle="ada")
    WaitlistEntry.objects.create(
        email="ada@gmail.com",
        preferred_username="ada",
        provider="google",
        confirmed_at=timezone.now(),
    )
    request = _request()
    with pytest.raises(ImmediateHttpResponse) as caught:
        get_adapter().pre_social_login(request, _google("ada@gmail.com"))
    assert caught.value.response["Location"] == "/#waitlist"
    assert NOT_INVITED in _text(request)
    assert not SocialAccount.objects.exists()


def test_google_refuses_unverified_ambiguous_and_locked_mailboxes(db):
    _invited("ada", "ada@gmail.com")
    request = _request()
    with pytest.raises(ImmediateHttpResponse) as caught:
        get_adapter().pre_social_login(request, _google("ada@gmail.com", verified=False))
    assert caught.value.response["Location"] == "/#waitlist"
    assert UNVERIFIED in _text(request)

    User.objects.create_user("one", email="ada@gmail.com", handle="one")
    User.objects.create_user("two", email="ada@gmail.com", handle="two")
    request = _request()
    with pytest.raises(ImmediateHttpResponse) as caught:
        get_adapter().pre_social_login(request, _google("ada@gmail.com", uid="google-two"))
    assert "can't be used" in _text(request)
    assert not SocialAccount.objects.exists()

    locked = User.objects.create_user("bea", email="bea@outlook.com", handle="bea", is_active=False)
    _invited("bea", "bea@outlook.com")
    SocialAccount.objects.create(user=locked, provider="google", uid="google-bea", extra_data={})
    request = _request()
    login = _google("bea@outlook.com", uid="google-bea")
    login.user = locked
    with pytest.raises(ImmediateHttpResponse) as caught:
        get_adapter().pre_social_login(request, login)
    assert caught.value.response["Location"] == "/"
    assert LOCKED in _text(request)


def test_a_locked_pocket_id_sign_in_is_sent_home(db):
    user = User.objects.create_user("ada", email="ada@gmail.com", handle="ada", is_active=False)
    request = _request()
    response = AccountAdapter().respond_user_inactive(request, user)
    assert response["Location"] == "/"
    assert "This account is locked." in _text(request)
