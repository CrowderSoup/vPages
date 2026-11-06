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


def test_share_requires_private(alice):
    services.publish(alice, "hello", [{"path": "index.html", "text": "hi"}], "public")
    client = Client()
    client.force_login(alice)
    client.post("/projects/hello/share/", {"email": "avery@example.com"})
    assert not alice.projects.get(slug="hello").grants.exists()
    client.post("/projects/hello/visibility/", {"visibility": "private"})
    client.post("/projects/hello/share/", {"email": "avery@example.com"})
    assert list(alice.projects.get(slug="hello").grants.values_list("email", flat=True)) == ["avery@example.com"]
