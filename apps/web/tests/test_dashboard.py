import pytest
from django.test import Client

from apps.pages import services
from apps.users.models import User


@pytest.fixture
def alice(db):
    return User.objects.create_user("alice", email="alice@example.com", handle="alice")


def test_logged_out_landing_has_login_and_waitlist(db):
    response = Client().get("/")
    body = response.content.decode()
    assert response.status_code == 200
    assert "Log in with Pocket ID" in body
    assert "Join the waitlist" in body
    assert 'name="company"' in body


def test_dashboard_lists_only_your_projects_and_deletes_in_two_steps(alice):
    services.publish(alice, "hello", [{"path": "index.html", "text": "hi"}], "public")
    other = User.objects.create_user("sam", email="sam@example.com", handle="sam")
    services.publish(other, "secret", [{"path": "index.html", "text": "no"}], "private")
    client = Client()
    client.force_login(alice)
    page = client.get("/")
    body = page.content.decode()
    assert "http://alice.testserver/hello/" in body
    assert "secret" not in body
    assert client.get("/projects/hello/delete/").status_code == 200
    assert alice.projects.filter(slug="hello").exists()
    token = services.make_delete_token(alice, "hello")
    done = client.post("/projects/hello/delete/", {"confirm_token": token})
    assert done.status_code == 302
    assert not alice.projects.exists()


def test_profile_editor_is_its_own_page(alice):
    client = Client()
    client.force_login(alice)
    home = client.get("/").content.decode()
    assert "Your pages" in home
    assert "Save profile" not in home
    assert 'href="/_profile"' in home
    assert "/_admin" not in home
    page = client.get("/_profile")
    assert page.status_code == 200
    body = page.content.decode()
    assert "Save profile" in body
    assert 'name="bio"' in body
    assert 'name="display_name"' in body
    assert client.get("/_profile", HTTP_HOST="alice.testserver").status_code == 404


def test_waitlist_review_is_operator_only(db):
    from django.utils import timezone

    from apps.waitlist.models import WaitlistEntry

    WaitlistEntry.objects.create(
        email="ada@gmail.com",
        preferred_username="ada",
        provider="google",
        confirmed_at=timezone.now(),
    )
    alice = User.objects.create_user("alice", email="alice@example.com", handle="alice")
    aaron = User.objects.create_user("crowdersoup", email="aaron@example.com", handle="crowdersoup")

    guest = Client()
    guest.force_login(alice)
    home = guest.get("/").content.decode()
    assert "ada@gmail.com" not in home
    assert "Waitlist" not in home
    assert guest.get("/_admin").status_code == 404

    owner = Client()
    owner.force_login(aaron)
    assert 'href="/_admin"' in owner.get("/").content.decode()
    page = owner.get("/_admin")
    assert page.status_code == 200
    body = page.content.decode()
    assert "ada@gmail.com" in body
    assert "<span class=\"error\">collision</span>" not in body
    assert owner.get("/_admin", HTTP_HOST="crowdersoup.testserver").status_code == 404
    assert Client().get("/_admin").status_code == 302


def test_share_requires_private(alice):
    services.publish(alice, "hello", [{"path": "index.html", "text": "hi"}], "public")
    client = Client()
    client.force_login(alice)
    client.post("/projects/hello/share/", {"email": "avery@example.com"})
    assert not alice.projects.get(slug="hello").grants.exists()
    client.post("/projects/hello/visibility/", {"visibility": "private"})
    client.post("/projects/hello/share/", {"email": "avery@example.com"})
    assert list(alice.projects.get(slug="hello").grants.values_list("email", flat=True)) == ["avery@example.com"]
