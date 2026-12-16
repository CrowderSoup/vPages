from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.users.models import User
from apps.waitlist.models import WaitlistEntry


def _confirmed(username, email, **extra):
    return WaitlistEntry.objects.create(
        email=email,
        preferred_username=username,
        provider="google",
        confirmed_at=timezone.now(),
        **extra,
    )


def _operator():
    user = User.objects.create_user("crowdersoup", email="aaron@example.com", handle="crowdersoup")
    client = Client()
    client.force_login(user)
    return client


def test_queue_searches_filters_and_invites(db):
    matched = _confirmed("darthdan", "brother@example.com")
    User.objects.create_user("dan", email="brother@example.com", handle="dan")
    clash = _confirmed("ada", "ada@gmail.com")
    User.objects.create_user("ada", email="other@example.com", handle="ada")
    owner = _operator()

    page = owner.get("/_admin")
    body = page.content.decode()
    assert page.status_code == 200
    assert "signed in as dan" in body
    assert f'action="{reverse("admin-invite", args=[matched.pk])}"' not in body
    assert f'action="{reverse("admin-revoke", args=[matched.pk])}"' not in body
    assert "<span class=\"error\">collision</span>" in body
    assert f'action="{reverse("admin-invite", args=[clash.pk])}"' in body

    found = owner.get("/_admin", {"q": "BROTHER", "status": "signed-in"})
    found_body = found.content.decode()
    assert "brother@example.com" in found_body
    assert "ada@gmail.com" not in found_body
    assert 'aria-current="page"' in found_body
    assert "No one matches." in owner.get("/_admin", {"q": "nobody"}).content.decode()

    invited = owner.post(
        reverse("admin-invite", args=[clash.pk]),
        {"next": "/_admin?q=ada&status=collision"},
        follow=True,
    )
    assert invited.redirect_chain[0][0] == "/_admin?q=ada&status=collision"
    assert "Invited ada@gmail.com." in invited.content.decode()
    clash.refresh_from_db()
    assert clash.invited_at is not None
    assert f'action="{reverse("admin-revoke", args=[clash.pk])}"' in invited.content.decode()

    stolen = owner.post(reverse("admin-invite", args=[clash.pk]), {"next": "https://evil.example/phish"})
    assert stolen.status_code == 302
    assert stolen["Location"] == "/_admin"
    assert "already signed in" not in stolen["Location"]


def test_revoke_and_invite_again_are_operator_actions(db):
    from django.core import mail

    entry = _confirmed("bea", "bea@outlook.com", invited_at=timezone.now())
    user = User.objects.create_user("bea", email="bea@outlook.com", handle="bea")
    owner = _operator()
    guest = Client()
    guest.force_login(User.objects.create_user("alice", email="alice@example.com", handle="alice"))
    url = reverse("admin-revoke", args=[entry.pk])

    assert guest.post(url).status_code == 404
    assert Client().post(url).status_code == 302
    assert owner.post(url, HTTP_HOST="crowdersoup.testserver").status_code == 404
    assert owner.post(reverse("admin-revoke", args=[999999])).status_code == 404

    locked = owner.post(url, follow=True)
    assert "Locked bea." in locked.content.decode()
    user.refresh_from_db()
    assert user.is_active is False
    again = owner.post(reverse("admin-invite", args=[entry.pk]), follow=True)
    assert "Invited bea@outlook.com again." in again.content.decode()
    user.refresh_from_db()
    assert user.is_active is True
    assert "bea@outlook.com" in mail.outbox[-1].body


def test_login_page_has_provider_buttons_and_landing_links_to_login(db):
    from django.conf import settings

    providers = {
        "openid_connect": settings.SOCIALACCOUNT_PROVIDERS["openid_connect"],
        "google": {"APPS": [{"client_id": "gid", "secret": "sec", "key": ""}]},
    }
    with override_settings(SOCIALACCOUNT_PROVIDERS=providers):
        page = Client().get("/")
        body = page.content.decode()
        assert body.count('href="/login/"') == 1
        assert 'action="/accounts/google/login/"' not in body
        assert "Sign in with Google" not in body
        assert "Log in with Pocket ID" not in body
        assert "https://accounts.google.com" in page["Content-Security-Policy"]

        login = Client().get("/login/", {"next": "/_profile"})
        login_body = login.content.decode()
        assert "Sign in with Google" in login_body
        assert "Continue with Pocket ID" in login_body
        assert b'action="/accounts/google/login/?next=%2F_profile"' in login.content
        assert b'action="/accounts/oidc/pocketid/login/?next=%2F_profile"' in login.content
